import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ bootstrap: vi.fn(), getSnapshot: vi.fn(), logout: vi.fn(), goto: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('$lib/stores/auth', () => ({ auth: mocks }));

import { api, ApiError } from '$lib/api/client';
import Consent from './+page.svelte';

const SIGN_IN = '/login?returnTo=%2Fhome-login';
const question = { request_id: 'q-1', instance: 'a.example.org', account: 'karel@example.com', handle: '@karel@k.example.org' };

describe('the question of another Cognis', () => {
  const location = window.location;
  const replace = vi.fn();

  beforeEach(() => {
    vi.resetAllMocks();
    mocks.getSnapshot.mockReturnValue({ status: 'authenticated' });
    vi.stubGlobal('location', { ...location, replace });
  });
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it.each([['Continue', true], ['Cancel', false]] as const)('names who asks and sends the answer: %s', async (button, approved) => {
    vi.spyOn(api.auth, 'loginConsent').mockResolvedValue(question);
    const answer = vi.spyOn(api.auth, 'answerLoginConsent').mockResolvedValue({ redirect_to: 'https://a.example.org/back' });
    render(Consent);
    expect(await screen.findByRole('heading', { name: 'Sign in to a.example.org?' })).toBeInTheDocument();
    expect(screen.getByText(question.handle)).toBeInTheDocument();
    expect(screen.getByText(question.account)).toBeInTheDocument();
    expect(answer).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith('https://a.example.org/back'));
    expect(answer).toHaveBeenCalledExactlyOnceWith({
      request_id: 'q-1', account: question.account, handle: question.handle, approved
    });
  });

  it('lets the person sign in first, also when the session ends meanwhile', async () => {
    const consent = vi.spyOn(api.auth, 'loginConsent').mockRejectedValue(new ApiError('Expired', { status: 401 }));
    mocks.getSnapshot.mockReturnValue({ status: 'anonymous' });
    render(Consent);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith(SIGN_IN, { replaceState: true }));
    expect(consent).not.toHaveBeenCalled();
    cleanup();
    mocks.goto.mockClear();
    mocks.getSnapshot.mockReturnValueOnce({ status: 'authenticated' });
    render(Consent);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith(SIGN_IN, { replaceState: true }));
  });

  it('offers another account', async () => {
    vi.spyOn(api.auth, 'loginConsent').mockResolvedValue(question);
    render(Consent);
    await fireEvent.click(await screen.findByRole('button', { name: 'Use another account' }));
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith(SIGN_IN, { replaceState: true }));
    expect(mocks.logout).toHaveBeenCalledOnce();
  });

  it('shows only the reason when there is nothing to answer', async () => {
    vi.spyOn(api.auth, 'loginConsent').mockResolvedValue(question);
    vi.spyOn(api.auth, 'answerLoginConsent').mockRejectedValue(new ApiError('This sign-in request has ended.', { status: 404 }));
    render(Consent);
    await fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This sign-in request has ended.');
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
