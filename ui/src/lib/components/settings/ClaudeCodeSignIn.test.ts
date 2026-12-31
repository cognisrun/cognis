import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ClaudeCodeSignIn from './ClaudeCodeSignIn.svelte';

const mocks = vi.hoisted(() => ({
  status: vi.fn(),
  start: vi.fn(),
  complete: vi.fn(),
  clear: vi.fn(),
}));

vi.mock('$lib/api/client', () => ({
  api: {
    llmProviders: {
      anthropicOAuthStatus: mocks.status,
      startAnthropicOAuth: mocks.start,
      completeAnthropicOAuth: mocks.complete,
      clearAnthropicOAuth: mocks.clear,
    },
  },
  asApiError: (error: unknown) => ({ message: error instanceof Error ? error.message : 'Request failed' }),
}));

vi.mock('$lib/stores/toasts', () => ({ addToast: vi.fn() }));

const AUTHORIZE = 'https://claude.ai/oauth/authorize?scope=user%3Ainference&state=s1';
// 1 March 2027, noon UTC: the same calendar day in every time zone the suite runs in.
const EXPIRES = Date.UTC(2027, 2, 1, 12) / 1000;

function status(overrides: Record<string, unknown>) {
  return {
    provider_id: 'claude', status: 'not_started', verification_url: null, authorization_url: null,
    redirect_uri: null, user_code: null, interval: null, expires_at: null, token_expires_at: null,
    ...overrides,
  };
}

describe('ClaudeCodeSignIn', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('asks to save a new provider before signing in', () => {
    render(ClaudeCodeSignIn, { providerId: '' });
    expect(screen.getByText('Save the provider, then sign in with Claude.')).toBeInTheDocument();
    expect(mocks.status).not.toHaveBeenCalled();
  });

  it('signs in with the pasted code and shows when the token expires', async () => {
    mocks.status.mockResolvedValueOnce(status({}));
    mocks.start.mockResolvedValueOnce(status({ status: 'pending', authorization_url: AUTHORIZE }));
    mocks.complete.mockResolvedValueOnce(status({ status: 'authorized', token_expires_at: EXPIRES }));
    const onchange = vi.fn();
    render(ClaudeCodeSignIn, { providerId: 'claude', onchange });

    await fireEvent.click(await screen.findByRole('button', { name: 'Sign in with Claude' }));
    expect(await screen.findByRole('link', { name: 'Open Claude sign-in' })).toHaveAttribute('href', AUTHORIZE);
    const finish = screen.getByRole('button', { name: 'Finish sign-in' });
    expect(finish).toBeDisabled();

    await fireEvent.input(screen.getByLabelText('Code from Claude'), { target: { value: ' code#s1 ' } });
    await fireEvent.click(finish);

    expect(mocks.complete).toHaveBeenCalledWith('claude', 'code#s1');
    expect(await screen.findByText(/Signed in with Claude\. The token works until .*2027/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeEnabled();
    expect(onchange).toHaveBeenCalledOnce();
  });

  it('says that the token expired and offers to sign in again', async () => {
    mocks.status.mockResolvedValueOnce(status({ status: 'token_expired', token_expires_at: EXPIRES }));
    render(ClaudeCodeSignIn, { providerId: 'claude' });
    expect(await screen.findByRole('alert')).toHaveTextContent(/The token expired on .*2027\. Sign in again\./);
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument();
  });

  it('signs out', async () => {
    mocks.status
      .mockResolvedValueOnce(status({ status: 'authorized', token_expires_at: EXPIRES }))
      .mockResolvedValueOnce(status({}));
    mocks.clear.mockResolvedValueOnce({ ok: true });
    render(ClaudeCodeSignIn, { providerId: 'claude' });
    await fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(mocks.clear).toHaveBeenCalledWith('claude');
    expect(await screen.findByRole('button', { name: 'Sign in with Claude' })).toBeInTheDocument();
  });

  it('shows the sign-out although the status cannot be read afterwards', async () => {
    mocks.status
      .mockResolvedValueOnce(status({ status: 'authorized', token_expires_at: EXPIRES }))
      .mockRejectedValueOnce(new Error('offline'));
    mocks.clear.mockResolvedValueOnce({ ok: true });
    const onchange = vi.fn();
    render(ClaudeCodeSignIn, { providerId: 'claude', onchange });
    await fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('button', { name: 'Sign in with Claude' })).toBeEnabled();
    expect(screen.queryByText(/Signed in with Claude/)).not.toBeInTheDocument();
    expect(onchange).toHaveBeenCalledOnce();
  });

  it('drops a sign-in that answers after another provider was opened', async () => {
    let answerStart!: (value: ReturnType<typeof status>) => void;
    mocks.status
      .mockResolvedValueOnce(status({ provider_id: 'a' }))
      .mockResolvedValueOnce(status({ provider_id: 'b', status: 'authorized', token_expires_at: EXPIRES }));
    mocks.start.mockReturnValueOnce(new Promise((resolve) => { answerStart = resolve; }));
    const view = render(ClaudeCodeSignIn, { providerId: 'a' });
    await fireEvent.click(await screen.findByRole('button', { name: 'Sign in with Claude' }));
    expect(mocks.start).toHaveBeenCalledWith('a');

    await view.rerender({ providerId: 'b' });
    expect(await screen.findByText(/Signed in with Claude/)).toBeInTheDocument();
    answerStart(status({ provider_id: 'a', status: 'pending', authorization_url: AUTHORIZE }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByRole('link', { name: 'Open Claude sign-in' })).not.toBeInTheDocument();
    expect(screen.getByText(/Signed in with Claude/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeEnabled();
  });

  it('lets a viewer see the sign-in but not change it', async () => {
    mocks.status.mockResolvedValueOnce(status({ status: 'authorized', token_expires_at: EXPIRES }));
    render(ClaudeCodeSignIn, { providerId: 'claude', readOnly: true });
    expect(await screen.findByRole('button', { name: 'Sign in again' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeDisabled();
  });
});
