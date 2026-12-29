import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Notification } from '$lib/types/api';

import ConversationPendingInteractions from './ConversationPendingInteractions.svelte';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  resolve: vi.fn(),
  completeMcpOAuth: vi.fn(),
  wsListener: null as ((event: {
    type?: string;
    conversation_id?: string;
    task_id?: string;
    managed_origin_conversation_id?: string;
    payload?: Record<string, unknown>;
    reason?: string;
    notification_id?: string;
  }) => void) | null,
  wsStateListener: null as ((state: { status: string }) => void) | null,
  wsInitialState: 'idle' as 'idle' | 'connected',
}));

vi.mock('$lib/api/client', () => ({
  api: {
    notifications: { list: mocks.list, resolve: mocks.resolve },
    tools: { completeMcpOAuth: mocks.completeMcpOAuth },
  },
  asApiError: (error: unknown) => ({
    message: error instanceof Error ? error.message : 'Request failed',
  }),
}));

vi.mock('$lib/ws/client', () => ({
  wsClient: {
    subscribe: vi.fn((listener: (event: {
      type?: string;
      conversation_id?: string;
      task_id?: string;
      managed_origin_conversation_id?: string;
      payload?: Record<string, unknown>;
      reason?: string;
    }) => void) => {
      mocks.wsListener = listener;
      return vi.fn();
    }),
  },
  wsState: {
    subscribe: vi.fn((listener: (state: { status: string }) => void) => {
      mocks.wsStateListener = listener;
      listener({ status: mocks.wsInitialState });
      return vi.fn();
    }),
  },
}));

function escalation(status = 'pending'): Notification {
  return {
    notification_id: 'notification-approval',
    notification_type: 'escalation',
    status,
    session_id: 'session-approval',
    task_id: null,
    step_name: null,
    step_run_id: null,
    resolution: null,
    resolved_at: null,
    conversation_id: 'conversation-one',
    created_at: new Date().toISOString(),
    payload: {
      tool_name: 'deploy_service',
      arguments_display: { environment: 'staging' },
      reasoning: 'Deployment changes external state.',
      risk: 'Service interruption',
      timeout_seconds: 300,
    },
  };
}

describe('ConversationPendingInteractions', () => {
  it.each(['managed_conversation_completed', 'deliverable_ready'])(
    'does not paint an empty floating request container for %s notifications',
    async notification_type => {
      mocks.list.mockResolvedValue([{ ...escalation(), notification_type }]);
      render(ConversationPendingInteractions, { conversationId: 'conversation-one', presentation: 'floating' });
      await waitFor(() => expect(screen.queryByTestId('pending-interactions-loading')).not.toBeInTheDocument());
      expect(screen.queryByTestId('pending-conversation-interactions')).not.toBeInTheDocument();
      expect(mocks.resolve).not.toHaveBeenCalled();
    },
  );

  it('still renders an actionable request alongside a passive completion notification', async () => {
    mocks.list.mockResolvedValue([escalation(), {
      ...escalation(), notification_id: 'notification-completed', notification_type: 'managed_conversation_completed',
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one', presentation: 'floating' });
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeVisible();
    expect(screen.getByTestId('pending-conversation-interactions')).toBeVisible();
  });

  it('resolves task-scoped authentication without displaying unrelated request kinds', async () => {
    mocks.list.mockResolvedValueOnce([
      escalation(),
      {
        ...escalation(),
        task_id: 'task-auth',
        notification_id: 'notification-auth',
        notification_type: 'auth_challenge',
        payload: { label: 'VPN code', message: 'Enter the one-time code.', kind: 'otp_code', required_fields: ['code'] },
      },
    ]).mockResolvedValue([]);
    render(ConversationPendingInteractions, { taskId: 'task-auth', notificationTypes: ['auth_challenge'] });
    const input = await screen.findByRole('textbox');
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledWith(null, { taskId: 'task-auth', signal: expect.any(AbortSignal) });
    await fireEvent.input(input, { target: { value: '492681' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Send response' }));
    await waitFor(() => expect(mocks.resolve).toHaveBeenCalledWith('notification-auth', { decision: 'continue', response: '492681' }));
  });

  it('refreshes task requests only for the matching task', async () => {
    vi.useFakeTimers();
    mocks.list.mockResolvedValue([]);
    render(ConversationPendingInteractions, { taskId: 'task-auth', notificationTypes: ['auth_challenge'] });
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
    mocks.wsListener?.({ type: 'auth_challenge', task_id: 'another-task' });
    await vi.advanceTimersByTimeAsync(50);
    expect(mocks.list).toHaveBeenCalledTimes(1);
    mocks.wsListener?.({ type: 'auth_challenge', task_id: 'task-auth' });
    await vi.advanceTimersByTimeAsync(50);
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
  });

  beforeEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
    mocks.list.mockReset();
    mocks.resolve.mockReset();
    mocks.wsListener = null;
    mocks.wsStateListener = null;
    mocks.wsInitialState = 'idle';
    mocks.list.mockResolvedValue([]);
    mocks.resolve.mockResolvedValue({ ok: true });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('owns and aborts read consumers on scope switch and unmount; late responses cannot publish or schedule work', async () => {
    const reads: Array<{ signal: AbortSignal; resolve: (value: unknown[]) => void }> = [];
    mocks.list.mockImplementation((_id: string, options: { signal: AbortSignal }) => new Promise(resolve => {
      reads.push({ signal: options.signal, resolve });
    }));
    const view = render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await waitFor(() => expect(reads).toHaveLength(1));
    await view.rerender({ conversationId: 'conversation-two' });
    await waitFor(() => expect(reads).toHaveLength(2));
    expect(reads[0].signal.aborted).toBe(true);
    expect(reads[1].signal.aborted).toBe(false);
    reads[0].resolve([escalation()]);
    expect(screen.queryByRole('button', { name: 'Approval required' })).toBeNull();
    // Queue a WS refresh immediately before teardown; it must not create
    // another consumer after the scope's subscription has been released.
    mocks.wsListener?.({ type: 'escalation', conversation_id: 'conversation-two' });
    view.unmount();
    expect(reads[1].signal.aborted).toBe(true);
    reads[1].resolve([escalation()]);
    await new Promise(resolve => setTimeout(resolve, 100));
    expect(mocks.list).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('button', { name: 'Approval required' })).toBeNull();
  });

  it('shows safe tool approval details and dispatches the canonical decision', async () => {
    mocks.list.mockResolvedValueOnce([escalation()]).mockResolvedValueOnce([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    expect(await screen.findByRole('button', { name: 'Approval required' })).toBeInTheDocument();
    // The human summary, the risk and the decision are in view; the tool, the payload and the IDs
    // sit behind the closed Details disclosure.
    expect(screen.getByText('Deployment changes external state.').closest('details')).toBeNull();
    expect(screen.getByText('Service interruption risk').closest('details')).toBeNull();
    const details = screen.getByText('Details').closest('details')!;
    expect(details).not.toHaveAttribute('open');
    for (const internal of ['deploy_service', /"environment": "staging"/, 'notification-approval', '/approve --id notification-approval', '/deny --id notification-approval']) {
      expect(screen.getByText(internal).closest('details')).toBe(details);
    }

    await fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    await waitFor(() => {
      expect(mocks.resolve).toHaveBeenCalledWith('notification-approval', {
        decision: 'approve',
        note: undefined,
      });
      expect(screen.queryByRole('button', { name: 'Approval required' })).not.toBeInTheDocument();
    });
  });

  it('shows bounded Gmail scope and the concrete reason without raw-payload expansion', async () => {
    const old = escalation();
    const item = {
      ...old,
      payload: {
        ...old.payload,
        tool_name: 'mcp_googleworkspace__search_gmail_messages',
        arguments_display: {
          query: 'after:2026/10/12 before:2026/10/14',
          page_size: 1,
          include_headers: false,
        },
        reasoning: 'Read at most one result to verify Gmail availability.',
        risk: 'low',
      },
    };
    mocks.list.mockResolvedValue([item]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    expect(await screen.findByText(item.payload.reasoning)).toBeInTheDocument();
    // With a reason in view, the query itself is in the raw payload under Details.
    expect(screen.getByText(/after:2026\/10\/12 before:2026\/10\/14/).closest('details')).not.toBeNull();
    expect(screen.getByText('page size')).toBeInTheDocument();
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('include headers')).toBeInTheDocument();
    expect(screen.getByText('false')).toBeInTheDocument();
    // The reason is in view; the scope fields wait behind Details.
    expect(screen.getByText(item.payload.reasoning).closest('details')).toBeNull();
    expect(screen.getByText('page size').closest('details')).not.toHaveAttribute('open');
    expect(mocks.resolve).not.toHaveBeenCalled();
  });

  it('uses an opaque bounded scroll surface only for floating presentation', async () => {
    mocks.list.mockResolvedValue([escalation()]);
    render(ConversationPendingInteractions, {
      conversationId: 'conversation-one',
      presentation: 'floating',
    });

    const panel = await screen.findByTestId('pending-conversation-interactions');
    expect(panel).toHaveAttribute('data-presentation', 'floating');
    expect(panel).toHaveClass(
      'max-h-full',
      'overflow-y-auto',
      'rounded-2xl',
      'border',
      'bg-elevated',
      'shadow-2xl',
    );
    expect(panel).not.toHaveClass('max-h-[45%]', 'shrink-0');
  });

  it('keeps the request visible and reports a resolution error', async () => {
    mocks.list.mockResolvedValue([escalation()]);
    mocks.resolve.mockRejectedValueOnce(new Error('Approval failed'));
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    await fireEvent.click(await screen.findByRole('button', { name: 'Approve' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Approval failed');
    expect(screen.getByRole('button', { name: 'Approval required' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled();
  });

  it('disables approval actions while resolution is pending', async () => {
    let finish: () => void = () => {};
    mocks.resolve.mockImplementation(() => new Promise<void>((done) => { finish = done; }));
    mocks.list.mockResolvedValue([escalation()]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    const approve = await screen.findByRole('button', { name: 'Approve' });
    await fireEvent.click(approve);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Submitting approval…' })).toBeDisabled();
    });
    finish();
  });

  it('refreshes and removes a resolved request after a conversation realtime event', async () => {
    vi.useFakeTimers();
    mocks.list.mockResolvedValueOnce([escalation()]).mockResolvedValueOnce([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Approval required' })).toBeInTheDocument());

    mocks.wsListener?.({ type: 'escalation_resolved', conversation_id: 'conversation-one' });
    await vi.advanceTimersByTimeAsync(50);

    await vi.waitFor(() => expect(screen.queryByRole('button', { name: 'Approval required' })).not.toBeInTheDocument());
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('hydrates a managed-origin escalation for the visible parent conversation', async () => {
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      conversation_id: 'conversation-child',
      payload: {
        ...escalation().payload,
        managed_origin_conversation_id: 'conversation-one',
      },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    expect(await screen.findByRole('button', { name: 'Approval required' })).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledWith('conversation-one', { signal: expect.any(AbortSignal) });
  });

  it('refreshes for a managed-origin event but ignores unrelated child approvals', async () => {
    vi.useFakeTimers();
    mocks.list.mockResolvedValueOnce([]).mockResolvedValueOnce([escalation()]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));

    mocks.wsListener?.({
      type: 'escalation',
      conversation_id: 'conversation-child',
      managed_origin_conversation_id: 'conversation-one',
    });
    await vi.advanceTimersByTimeAsync(50);
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Approval required' })).toBeInTheDocument());

    mocks.wsListener?.({
      type: 'escalation_resolved',
      conversation_id: 'conversation-unrelated-child',
      managed_origin_conversation_id: 'conversation-unrelated-parent',
    });
    await vi.advanceTimersByTimeAsync(50);

    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('removes a managed-origin escalation after its resolution event', async () => {
    vi.useFakeTimers();
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      conversation_id: 'conversation-child',
      payload: {
        ...escalation().payload,
        managed_origin_conversation_id: 'conversation-one',
      },
    }]).mockResolvedValueOnce([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Approval required' })).toBeInTheDocument());

    mocks.wsListener?.({
      type: 'escalation_resolved',
      conversation_id: 'conversation-child',
      managed_origin_conversation_id: 'conversation-one',
    });
    await vi.advanceTimersByTimeAsync(50);

    await vi.waitFor(() => expect(screen.queryByRole('button', { name: 'Approval required' })).not.toBeInTheDocument());
  });

  it('refetches after notification invalidation and WebSocket recovery', async () => {
    vi.useFakeTimers();
    mocks.list.mockResolvedValue([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));

    mocks.wsListener?.({
      type: 'scope_invalidated',
      reason: 'notification_state_changed',
      conversation_id: 'conversation-one',
    });
    await vi.advanceTimersByTimeAsync(50);
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));

    mocks.wsStateListener?.({ status: 'connected' });
    await vi.advanceTimersByTimeAsync(50);
    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(3));
  });

  it('does not duplicate initial hydration when the WebSocket is already connected', async () => {
    mocks.wsInitialState = 'connected';
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
  });

  it('ignores ordinary realtime frames', async () => {
    mocks.list.mockResolvedValueOnce([escalation()]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    await screen.findByRole('button', { name: 'Approval required' });

    mocks.wsListener?.({ type: 'chunk', conversation_id: 'conversation-one' });
    await new Promise((done) => setTimeout(done, 75));

    expect(mocks.list).toHaveBeenCalledTimes(1);
  });

  it('renders a structured question and submits its canonical response payload', async () => {
    mocks.list
      .mockResolvedValueOnce([{
        ...escalation(),
        notification_id: 'notification-question',
        notification_type: 'step_question',
        payload: {
          question: 'Choose a rollout mode.',
          questions: [{
            id: 'rollout',
            question: 'Choose a rollout mode.',
            options: [{ id: 'canary', label: 'Canary', description: null }],
            multiple: false,
            allow_custom: false,
            required: true,
          }],
        },
      }])
      .mockResolvedValueOnce([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    await fireEvent.click(await screen.findByText('Canary'));
    const toggle = screen.getByRole('button', { name: 'Assistant requested more input' });
    await fireEvent.click(toggle);
    expect(screen.queryByRole('button', { name: 'Send response' })).toBeNull();
    expect(mocks.resolve).not.toHaveBeenCalled();
    await fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: 'Send response' })).toBeEnabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Send response' }));

    await waitFor(() => expect(mocks.resolve).toHaveBeenCalledWith(
      'notification-question',
      {
        decision: 'continue',
        response_payload: {
          answers: [{
            question_id: 'rollout',
            selected_option_ids: ['canary'],
            custom_answer: null,
          }],
        },
      },
    ));
  });

  it('retires a question answered in another chat even when an older read finishes late', async () => {
    const question: Notification = {
      ...escalation(),
      notification_id: 'notification-question',
      notification_type: 'step_question',
      payload: { question: 'Choose a rollout mode.', questions: [{
        id: 'rollout', question: 'Choose a rollout mode.',
        options: [{ id: 'canary', label: 'Canary', description: null }],
        multiple: false, allow_custom: false, required: true,
      }] },
    };
    let finishOldRead!: (items: Notification[]) => void;
    mocks.list.mockResolvedValueOnce([question])
      .mockImplementationOnce(() => new Promise<Notification[]>(resolve => { finishOldRead = resolve; }))
      .mockResolvedValue([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    expect(await screen.findByRole('button', { name: 'Send response' })).toBeInTheDocument();
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(finishOldRead).toBeDefined());
    mocks.wsListener?.({
      type: 'workflow_step_question_resolved', conversation_id: 'conversation-one',
      notification_id: question.notification_id,
    });
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Send response' })).toBeNull());
    finishOldRead([question]);
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Send response' })).toBeNull());
  });

  it('reconciles a missed question resolution from canonical state invalidation', async () => {
    mocks.list.mockResolvedValueOnce([escalation()]).mockResolvedValue([]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeInTheDocument();
    mocks.wsListener?.({ type: 'conversation_state_delta', conversation_id: 'conversation-one' });
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull());
  });

  it('exposes OAuth authorization without offering an invalid continue action', async () => {
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      notification_id: 'notification-oauth',
      notification_type: 'auth_challenge',
      payload: {
        kind: 'oauth_authorization',
        message: 'Authorize the MCP provider.',
        metadata: { authorization_url: 'https://auth.example.test/authorize' },
      },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    const link = await screen.findByRole('link', { name: 'Open authorization' });
    expect(link).toHaveAttribute('href', 'https://auth.example.test/authorize');
    expect(screen.queryByRole('button', { name: 'Send response' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  });

  it('does not render a response form for OAuth authorization without a usable URL', async () => {
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      notification_id: 'notification-oauth-invalid',
      notification_type: 'auth_challenge',
      payload: {
        kind: 'oauth_authorization',
        message: 'Authorization is no longer available.',
        metadata: { authorization_url: 'not-a-url' },
      },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    expect(await screen.findByText('Authorization is no longer available.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open authorization' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Send response' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  });

  it('renders a device-code link with its user code', async () => {
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      notification_id: 'notification-device-code',
      notification_type: 'auth_challenge',
      payload: {
        kind: 'oauth_authorization',
        metadata: {
          verification_uri: 'https://auth.example.test/device',
          user_code: 'ABCD-1234',
        },
      },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    const open = await screen.findByRole('link', { name: 'Open authorization' });
    expect(open).toHaveAttribute('href', 'https://auth.example.test/device');
    expect(open).toHaveAttribute('target', '_blank');
    expect(screen.getByText('ABCD-1234')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Complete' })).not.toBeInTheDocument();
  });

  it('completes a localhost authorization from the pasted browser address', async () => {
    const callback = 'http://127.0.0.1:8976/oauth/callback?code=c&state=s';
    mocks.list.mockResolvedValueOnce([{
      ...escalation(),
      notification_id: 'notification-loopback',
      notification_type: 'auth_challenge',
      payload: {
        kind: 'oauth_authorization',
        metadata: {
          authorization_url: 'https://auth.example.test/authorize?state=s',
          callback_mode: 'loopback_manual',
          provider: 'mcp',
          subject_id: 'mcp-1',
          redirect_uri: 'http://127.0.0.1:8976/oauth/callback',
        },
      },
    }]);
    mocks.list.mockResolvedValue([]);
    mocks.completeMcpOAuth.mockResolvedValueOnce({ connected: true });
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    expect(await screen.findByRole('link', { name: 'Open authorization' }))
      .toHaveAttribute('href', 'https://auth.example.test/authorize?state=s');
    await fireEvent.input(screen.getByRole('textbox'), { target: { value: callback } });
    await fireEvent.click(screen.getByRole('button', { name: 'Complete' }));

    await waitFor(() => expect(mocks.completeMcpOAuth).toHaveBeenCalledWith('mcp-1', callback));
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Open authorization' })).not.toBeInTheDocument());
  });

  it('shows every pending request oldest first and answers each on its own', async () => {
    const question = (id: string, createdAt: string, text: string, option: string): Notification => ({
      ...escalation(),
      notification_id: id,
      notification_type: 'step_question',
      created_at: createdAt,
      payload: {
        question: text,
        questions: [{
          id: 'choice',
          question: text,
          options: [{ id: option.toLowerCase(), label: option, description: null }],
          multiple: false,
          allow_custom: false,
          required: true,
        }],
      },
    });
    const first = question('question-first', '2026-01-01T10:00:00Z', 'First question?', 'Alpha');
    const second = question('question-second', '2026-01-01T10:05:00Z', 'Second question?', 'Beta');
    const signIn: Notification = {
      ...escalation(),
      notification_id: 'auth-code',
      notification_type: 'auth_challenge',
      created_at: '2026-01-01T10:10:00Z',
      payload: { label: 'VPN code', message: 'Enter the one-time code.', kind: 'otp_code', required_fields: ['code'] },
    };
    // The server lists newest first.
    mocks.list.mockResolvedValueOnce([signIn, second, first]).mockResolvedValue([signIn, second]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    await screen.findByText('Alpha');
    const panels = ['question-first', 'question-second', 'auth-code']
      .map((id) => document.getElementById(`pending-input-${id}`) as HTMLElement);
    expect(panels.every(Boolean)).toBe(true);
    expect(panels[0].compareDocumentPosition(panels[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(panels[1].compareDocumentPosition(panels[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await fireEvent.click(within(panels[0]).getByText('Alpha'));
    await fireEvent.click(within(panels[0]).getByRole('button', { name: 'Send response' }));

    await waitFor(() => expect(mocks.resolve).toHaveBeenCalledTimes(1));
    expect(mocks.resolve).toHaveBeenCalledWith('question-first', expect.objectContaining({ decision: 'continue' }));
    await waitFor(() => expect(document.getElementById('pending-input-question-first')).toBeNull());
    expect(document.getElementById('pending-input-question-second')).not.toBeNull();
    expect(document.getElementById('pending-input-auth-code')).not.toBeNull();
  });

  it('sends one decision when a credential form is submitted twice in a row', async () => {
    let finish: () => void = () => {};
    mocks.resolve.mockImplementation(() => new Promise<void>((done) => { finish = done; }));
    mocks.list.mockResolvedValue([{
      ...escalation(),
      notification_id: 'credential-token',
      notification_type: 'credential_request',
      payload: { credential_id: 'service-token', kind: 'token', label: 'Service token', required_fields: ['token'] },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    await screen.findByText('Service token');
    await fireEvent.input(document.querySelector('input[type="password"]') as HTMLInputElement, { target: { value: 'secret-value' } });
    const save = screen.getByRole('button', { name: 'Save and resume' });
    void fireEvent.click(save);
    void fireEvent.click(save);
    await waitFor(() => expect(mocks.resolve).toHaveBeenCalled());

    expect(mocks.resolve).toHaveBeenCalledTimes(1);
    finish();
  });

  it('approves a link request without any value form and sends no credential payload', async () => {
    mocks.resolve.mockResolvedValue(undefined);
    mocks.list.mockResolvedValue([{
      ...escalation(),
      notification_id: 'credential-link',
      notification_type: 'credential_request',
      payload: {
        credential_id: 'mail',
        kind: 'username_password',
        label: 'Mail account',
        required_fields: [],
        link: {
          connection_id: 'vault',
          item_id: 'item-1',
          item_name: 'Mail account',
          item_type: 'login',
          field_names: ['password', 'username'],
        },
      },
    }]);
    render(ConversationPendingInteractions, { conversationId: 'conversation-one' });

    const summary = await screen.findByTestId('credential-link-summary');
    expect(summary).toHaveTextContent('Vaultwarden');
    expect(summary).toHaveTextContent('password, username');
    expect(document.querySelectorAll('input, textarea')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: 'Save and resume' })).toBeNull();

    expect(screen.queryByRole('button', { name: /cancel/i })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(mocks.resolve).toHaveBeenCalledTimes(1));
    expect(mocks.resolve).toHaveBeenCalledWith('credential-link', { decision: 'approve' });
    expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument();
  });
});
