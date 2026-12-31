import { fetchWithTimeout } from '$lib/api/fetch';
import { apiUrl, getApiBaseUrl } from '$lib/config';
import { isNativeHost, postNative } from '$lib/native/host';
import type { AuthMethodsResponse, SsoProvider } from '$lib/types/api';

/**
 * Single sign-on in the web app (docs/specs/07-security-identity.md, Single sign-on).
 *
 * A browser leaves for the provider and comes back to `/login?sso=return`, where `auth.finishSso`
 * finishes. The Mac app cannot follow the browser there: it signs in in a system web authentication
 * session and hands the result back to this page, bound to a secret only this page knows.
 */

const METHODS_TIMEOUT_MS = 5_000;
const MAX_RETURN_PATH_LENGTH = 1024;
const MAX_RESULT_LENGTH = 8192;

/**
 * A path on this site to continue at after sign-in; anything else becomes `/`. Nothing a browser could
 * read as another host passes (`//host`, `/\host`). The server applies the same rule.
 */
export function safeReturnPath(raw: string | null | undefined): string {
  if (!raw || raw.length > MAX_RETURN_PATH_LENGTH) return '/';
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return '/';
  for (let index = 0; index < raw.length; index++) {
    const code = raw.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) return '/';
  }
  return raw;
}

/** The provider sends the browser back to the public address; the page has to be there too. */
function ssoPossibleHere(): boolean {
  if (typeof window === 'undefined' || window.top !== window) return false;
  const base = getApiBaseUrl();
  if (!base) return true;
  try {
    return new URL(base, window.location.origin).origin === window.location.origin;
  } catch {
    return false;
  }
}

const PROVIDER_ID = /^[a-z0-9][a-z0-9-]{0,31}$/;
const PROVIDER_TYPES = new Set(['oidc', 'gitlab', 'google', 'microsoft', 'github']);

/** The identity providers of this server; empty when there are none or the server cannot say. */
export async function loadSsoProviders(): Promise<SsoProvider[]> {
  if (!ssoPossibleHere()) return [];
  try {
    const response = await fetchWithTimeout(apiUrl('/api/auth/methods'), { credentials: 'include' }, {
      timeoutMs: METHODS_TIMEOUT_MS
    });
    if (!response.ok) return [];
    const sso = ((await response.json()) as Partial<AuthMethodsResponse>).sso;
    if (!Array.isArray(sso)) return [];
    return sso.filter((item): item is SsoProvider => !!item && typeof item.id === 'string'
      && PROVIDER_ID.test(item.id) && typeof item.name === 'string' && PROVIDER_TYPES.has(item.type));
  } catch {
    return [];
  }
}

/** Where the browser goes to sign in with a provider and end at `returnTo`. */
export function ssoStartUrl(provider: string, returnTo: string): string {
  const query = new URLSearchParams({ return_to: safeReturnPath(returnTo) });
  return `${apiUrl(`/api/auth/sso/${encodeURIComponent(provider)}/start`)}?${query}`;
}

/** How the browser came back from a provider, as the server put it in the address. */
export interface SsoOutcome {
  outcome: 'return' | 'cancelled' | 'failed';
  provider: string | null;
  reason: string | null;
}

/** Read the outcome from the address and remove it there, so that a reload does not repeat it. */
export function takeSsoOutcome(): SsoOutcome | null {
  const url = new URL(window.location.href);
  const outcome = url.searchParams.get('sso');
  if (outcome !== 'return' && outcome !== 'cancelled' && outcome !== 'failed') return null;
  const provider = url.searchParams.get('provider');
  const reason = url.searchParams.get('reason');
  for (const name of ['sso', 'provider', 'reason']) url.searchParams.delete(name);
  window.history.replaceState(window.history.state, '', url);
  return { outcome, provider: provider && PROVIDER_ID.test(provider) ? provider : null, reason };
}

const FAILURES: Record<string, string> = {
  expired: 'This sign-in took too long or began in another browser. Start again.',
  unavailable: '{provider} is not available right now. Try again in a moment.',
  not_found: 'This sign-in method is not available here.',
  provider_denied: '{provider} refused the sign-in.'
};

/** What to tell the person about an outcome that came back in the address. */
export function ssoOutcomeMessage(outcome: SsoOutcome, providerName: string | null): string {
  const provider = providerName ?? 'The provider';
  if (outcome.outcome === 'cancelled') return `You cancelled the sign-in at ${provider}.`;
  // The reason comes from the address: only own keys are messages.
  const template = outcome.reason && Object.hasOwn(FAILURES, outcome.reason)
    ? FAILURES[outcome.reason]
    : 'Single sign-on did not work. Try again.';
  return template.replace('{provider}', provider);
}

/** Whether the sign-in runs in the Mac app's web authentication session instead of this page. */
export function ssoRunsNatively(): boolean {
  return isNativeHost();
}

interface PendingNativeSignIn {
  provider: string;
  resolve: (result: string) => void;
  reject: (error: Error) => void;
}

let pending: PendingNativeSignIn | null = null;

function base64url(bytes: Uint8Array): string {
  let text = '';
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * Sign in with a provider in the Mac app. Resolves with what `auth.finishSso` takes: the result the app's
 * session ended with, and the secret whose challenge started it. Neither works without the other.
 */
export async function nativeSsoSignIn(provider: string): Promise<{ result: string; secret: string }> {
  const secret = base64url(crypto.getRandomValues(new Uint8Array(32)));
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret));
  const challenge = base64url(new Uint8Array(digest));
  pending?.reject(new Error('Another sign-in started.'));
  pending = null;
  const result = await new Promise<string>((resolve, reject) => {
    pending = { provider, resolve, reject };
    if (!postNative('sign-in', { provider, challenge })) {
      pending = null;
      reject(new Error('This app cannot open the sign-in. Update it, or use a browser.'));
    }
  });
  return { result, secret };
}

/** The Mac app's answer to `nativeSsoSignIn`. Anything that does not match the open request is dropped. */
export function receiveNativeSignIn(command: Record<string, unknown>): void {
  const current = pending;
  if (!current || command.provider !== current.provider) return;
  pending = null;
  if (typeof command.result === 'string' && command.result.length > 0 && command.result.length <= MAX_RESULT_LENGTH) {
    current.resolve(command.result);
  } else if (command.error === 'cancelled') {
    current.reject(new Error('You cancelled the sign-in.'));
  } else {
    current.reject(new Error('Single sign-on did not work. Try again.'));
  }
}
